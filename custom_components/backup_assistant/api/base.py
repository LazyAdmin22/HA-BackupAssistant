"""Destination abstraction shared by all Backup Assistant storage targets.

Each destination (Azure Blob, OneDrive/SharePoint, SMB) implements this
interface. The single generic backup agent in ``backup.py`` delegates to it, so
all destinations behave the same way towards the Home Assistant backup manager.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

from homeassistant.components.backup import AgentBackup, suggested_filename


class DestinationError(Exception):
    """Generic error talking to a destination."""


class DestinationAuthError(DestinationError):
    """Credentials were rejected (expired secret, revoked consent, ...)."""


class DestinationPermissionError(DestinationError):
    """Authenticated, but not allowed (missing RBAC role / site grant / ACL)."""


class DestinationNotFoundError(DestinationError):
    """The configured location (container, folder, share) does not exist."""


class BackupFileNotFoundError(DestinationError):
    """The requested backup does not exist at the destination."""


type OpenStream = Callable[[], Coroutine[Any, Any, AsyncIterator[bytes]]]
type ProgressCallback = Callable[[int], None]


def backup_filename(backup: AgentBackup) -> str:
    """Return the file name used for a backup archive."""
    return suggested_filename(backup)


def metadata_filename(tar_name: str) -> str:
    """Return the sidecar metadata file name for a backup archive."""
    return f"{tar_name.removesuffix('.tar')}.metadata.json"


class BackupDestination(ABC):
    """A place where backups are stored."""

    @abstractmethod
    async def async_validate(self) -> None:
        """Verify connectivity and write/read/delete permissions.

        Used by the config flow. Raises a DestinationError subclass on failure.
        """

    @abstractmethod
    async def async_check_connection(self) -> None:
        """Cheap connectivity/auth check used at integration setup."""

    @abstractmethod
    async def async_list_backups(self) -> list[AgentBackup]:
        """List all backups stored at the destination."""

    @abstractmethod
    async def async_upload_backup(
        self,
        *,
        open_stream: OpenStream,
        backup: AgentBackup,
        on_progress: ProgressCallback,
    ) -> None:
        """Upload a backup archive and its metadata."""

    @abstractmethod
    async def async_download_backup(self, backup_id: str) -> AsyncIterator[bytes]:
        """Return a byte stream of the backup archive."""

    @abstractmethod
    async def async_delete_backup(self, backup_id: str) -> None:
        """Delete a backup archive and its metadata."""

    async def async_get_quota(self) -> tuple[int | None, int | None]:
        """Return (used_bytes, total_bytes) if the destination reports it."""
        return (None, None)

    async def async_close(self) -> None:
        """Release resources."""

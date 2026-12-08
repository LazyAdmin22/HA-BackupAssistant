"""Azure Blob destination tests with a fake SDK container client."""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from azure.core.exceptions import (
    ClientAuthenticationError,
    HttpResponseError,
    ResourceNotFoundError,
)

from custom_components.backup_assistant.api.base import (
    BackupFileNotFoundError,
    DestinationAuthError,
    DestinationError,
    DestinationNotFoundError,
    DestinationPermissionError,
)
from custom_components.backup_assistant.api.blob import AzureBlobDestination
from custom_components.backup_assistant.api.entra import (
    InvalidCertificateError,
    build_credential,
)

from .conftest import AZURE_DATA, TEST_BACKUP


class FakeContainer:
    """Minimal async ContainerClient."""

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.blobs: dict[str, tuple[bytes, dict]] = {}
        self.error: Exception | None = None
        self.closed = False

    async def list_blobs(self, **kwargs) -> AsyncIterator[SimpleNamespace]:
        if self.error:
            raise self.error
        for name, (_, metadata) in list(self.blobs.items()):
            yield SimpleNamespace(name=name, metadata=metadata)

    async def upload_blob(
        self,
        name,
        data,
        length=None,
        metadata=None,
        overwrite=False,
        progress_hook=None,
    ):
        if self.error:
            raise self.error
        if isinstance(data, bytes):
            content = data
        else:
            content = b"".join([chunk async for chunk in data])
        if progress_hook:
            await progress_hook(len(content), length)
        self.blobs[name] = (content, metadata or {})

    async def download_blob(self, name):
        content = self.blobs[name][0]

        async def _chunks():
            yield content

        return SimpleNamespace(
            readall=AsyncMock(return_value=content), chunks=lambda: _chunks()
        )

    async def delete_blob(self, name):
        del self.blobs[name]

    async def close(self):
        self.closed = True


@pytest.fixture
def container() -> FakeContainer:
    return FakeContainer()


@pytest.fixture
def dest(container: FakeContainer) -> AzureBlobDestination:
    credential = AsyncMock()
    return AzureBlobDestination(
        credential,
        "contoso",
        "backups",
        client_factory=lambda **kw: (container.kwargs.update(kw), container)[1],
    )


async def _open_stream() -> AsyncIterator[bytes]:
    async def _gen():
        yield b"abc"
        yield b"def"

    return _gen()


async def test_round_trip(dest: AzureBlobDestination, container: FakeContainer) -> None:
    """Upload stores metadata; list/download/delete find it again."""
    assert container.kwargs["account_url"] == "https://contoso.blob.core.windows.net"
    await dest.async_validate()
    assert container.blobs == {}

    progress: list[int] = []
    await dest.async_upload_backup(
        open_stream=_open_stream, backup=TEST_BACKUP, on_progress=progress.append
    )
    assert progress == [6]
    ((name, (_, metadata)),) = container.blobs.items()
    assert name.endswith(".tar")
    assert metadata["backup_id"] == "abc123"

    container.blobs["unrelated.txt"] = (b"x", {})
    assert await dest.async_list_backups() == [TEST_BACKUP]

    stream = await dest.async_download_backup("abc123")
    assert b"".join([c async for c in stream]) == b"abcdef"

    await dest.async_delete_backup("abc123")
    with pytest.raises(BackupFileNotFoundError):
        await dest.async_delete_backup("abc123")
    await dest.async_check_connection()
    await dest.async_close()
    assert container.closed


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ClientAuthenticationError("x"), DestinationAuthError),
        (ResourceNotFoundError("x"), DestinationNotFoundError),
        (
            HttpResponseError(
                response=SimpleNamespace(
                    status_code=403, reason="Forbidden", headers={}, text=lambda: ""
                )
            ),
            DestinationPermissionError,
        ),
        (HttpResponseError("x"), DestinationError),
    ],
)
async def test_error_mapping(
    dest: AzureBlobDestination, container: FakeContainer, error, expected
) -> None:
    """SDK errors are translated."""
    container.error = error
    with pytest.raises(expected):
        await dest.async_check_connection()


def test_build_credential() -> None:
    """Secret credential is built; bad PEM is rejected."""
    assert build_credential(AZURE_DATA) is not None
    with pytest.raises(InvalidCertificateError):
        build_credential(
            {**AZURE_DATA, "certificate_pem": "-----BEGIN CERTIFICATE-----"}
        )
    with pytest.raises(InvalidCertificateError):
        build_credential(
            {
                **AZURE_DATA,
                "certificate_pem": "-----BEGIN PRIVATE KEY-----\nnot-base64\n-----END PRIVATE KEY-----",
            }
        )

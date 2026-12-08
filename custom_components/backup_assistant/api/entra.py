"""Microsoft Entra ID credential handling (app registration / service principal).

The recommended setup is a single-tenant app registration that authenticates
with a certificate (client-credentials flow). A client secret is supported as a
fallback. No user sign-in and no storage account keys are involved.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from azure.identity.aio import CertificateCredential, ClientSecretCredential

from ..const import (
    CONF_CERTIFICATE,
    CONF_CERTIFICATE_PASSWORD,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_TENANT_ID,
)


class InvalidCertificateError(ValueError):
    """The supplied PEM could not be parsed or has no private key."""


type EntraCredential = CertificateCredential | ClientSecretCredential


def build_credential(data: Mapping[str, Any]) -> EntraCredential:
    """Create an async Azure credential from config entry data.

    Must be called in an executor: parsing the certificate is CPU bound and
    azure-identity may touch the file system while initialising.
    """
    tenant_id: str = data[CONF_TENANT_ID]
    client_id: str = data[CONF_CLIENT_ID]
    if pem := data.get(CONF_CERTIFICATE):
        password = data.get(CONF_CERTIFICATE_PASSWORD) or None
        if "PRIVATE KEY" not in pem:
            raise InvalidCertificateError("PEM does not contain a private key")
        try:
            return CertificateCredential(
                tenant_id,
                client_id,
                certificate_data=pem.encode(),
                password=password.encode() if password else None,
            )
        except (ValueError, TypeError) as err:
            raise InvalidCertificateError(str(err)) from err
    return ClientSecretCredential(tenant_id, client_id, data[CONF_CLIENT_SECRET])

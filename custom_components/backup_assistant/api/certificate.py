"""Self-signed certificates for the Entra ID app registration.

Home Assistant creates the key pair itself, so the private key never leaves it.
Only the public certificate is uploaded to the app registration.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

VALIDITY = timedelta(days=365)
CLOCK_SKEW = timedelta(minutes=5)


@dataclass(frozen=True)
class GeneratedCertificate:
    """A new key pair."""

    pem: str  # certificate and unencrypted private key
    public_base64: str  # DER certificate on one line, safe to show and share


def generate_certificate() -> GeneratedCertificate:
    """Create a certificate. Run in an executor: key generation is CPU bound."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ha-backup-assistant")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - CLOCK_SKEW)
        .not_valid_after(now + VALIDITY)
        .sign(key, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    der = certificate.public_bytes(serialization.Encoding.DER)
    return GeneratedCertificate(pem.decode(), base64.b64encode(der).decode())


def certificate_expiry(pem: str) -> datetime | None:
    """Return when the certificate in ``pem`` expires, or None if unreadable."""
    try:
        certificates = x509.load_pem_x509_certificates(pem.encode())
    except ValueError:
        return None
    return certificates[0].not_valid_after_utc if certificates else None

# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""TLS certificates: a self-signed one, and the check of one supplied.

Generates RSA 4096-bit certificates with SAN for localhost and optional hostnames.
"""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.utils.secure_write import atomic_secret_write


if TYPE_CHECKING:
    from pathlib import Path


def write_certificate(cert_path: Path, data: bytes) -> None:
    """Write the certificate atomically, so nginx never reads half of one."""
    atomic_secret_write(cert_path, data, prefix=".server_crt_")


def write_private_key(key_path: Path, data: bytes) -> None:
    """Write the private key atomically with owner-only permissions.

    Thin wrapper over the shared ``atomic_secret_write`` helper (this
    function was one of its two extraction sources); kept so cert-path
    callers read domain language.
    """
    atomic_secret_write(key_path, data, prefix=".server_key_")


def check_certificate_pair(cert_pem: bytes, key_pem: bytes) -> None:
    """Refuse a certificate and key that no server could use together.

    Args:
        cert_pem: PEM certificate, followed by its chain if there is one.
        key_pem: PEM private key, without a passphrase.

    Raises:
        ValidationError: Either cannot be read, the certificate has expired or is not
            valid yet, or the key is another certificate's.
    """
    encoding = serialization.Encoding.DER
    public = serialization.PublicFormat.SubjectPublicKeyInfo
    try:
        certificate = x509.load_pem_x509_certificates(cert_pem)[0]
        certified = certificate.public_key().public_bytes(encoding, public)
    except (ValueError, UnsupportedAlgorithm) as exc:
        msg = "The certificate file is not a PEM certificate"
        raise ValidationError(msg, field="cert_file") from exc
    now = datetime.now(UTC)
    if certificate.not_valid_after_utc < now:
        msg = f"The certificate expired on {certificate.not_valid_after_utc:%Y-%m-%d}"
        raise ValidationError(msg, field="cert_file")
    if certificate.not_valid_before_utc > now:
        msg = f"The certificate is not valid before {certificate.not_valid_before_utc:%Y-%m-%d}"
        raise ValidationError(msg, field="cert_file")
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        msg = "The key file is not a PEM private key without a passphrase"
        raise ValidationError(msg, field="key_file") from exc
    if key.public_key().public_bytes(encoding, public) != certified:
        msg = "The key does not belong to the certificate"
        raise ValidationError(msg, field="key_file")


def generate_self_signed_cert(
    *,
    cert_path: Path,
    key_path: Path,
    hostname: str | None = None,
    validity_days: int = 365,
) -> None:
    """Generate a self-signed TLS certificate and private key.

    Args:
        cert_path: Path to write the PEM certificate file.
        key_path: Path to write the PEM private key file.
        hostname: Optional additional hostname for SAN.
        validity_days: Certificate validity in days (default 365).

    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "ChaosCypher"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ChaosCypher"),
        ]
    )

    san_entries: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
    ]
    if hostname:
        san_entries.append(x509.DNSName(hostname))

    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=validity_days))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)

    write_certificate(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    write_private_key(
        key_path,
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ),
    )

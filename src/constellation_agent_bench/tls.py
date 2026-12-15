"""Ephemeral two-cert TLS generator (CA:TRUE root + CA:FALSE leaf) and combined CA bundle."""
from __future__ import annotations

import datetime
import ipaddress
import os
import ssl
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


@dataclass(frozen=True)
class EphemeralTLSBundle:
    ca_cert_path: Path
    combined_ca_bundle_path: Path
    leaf_cert_path: Path
    leaf_key_path: Path

    def server_ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=str(self.leaf_cert_path), keyfile=str(self.leaf_key_path))
        return ctx


def _find_system_ca_bundle() -> Path | None:
    candidates = [
        os.environ.get("SSL_CERT_FILE"),
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ssl/cert.pem",
    ]
    for item in candidates:
        if item:
            p = Path(item)
            if p.is_file():
                return p
    return None


def create_ephemeral_tls_bundle(
    directory: Path,
    *,
    san_ips: tuple[str, ...] = ("127.0.0.1",),
    san_dns: tuple[str, ...] = ("localhost",),
) -> EphemeralTLSBundle:
    """Create a strict two-cert chain: root CA (CA:TRUE) signing a leaf cert (CA:FALSE)."""
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)

    now = datetime.datetime.now(datetime.timezone.utc)
    valid_from = now - datetime.timedelta(minutes=5)
    valid_to = now + datetime.timedelta(days=2)

    # 1. Self-signed Root CA (CA:TRUE)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Constellation Bench Ephemeral Root CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_to)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    # 2. Separate Leaf Server Cert (CA:FALSE) with exact SANs
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf_subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    san_entries: list[x509.GeneralName] = [
        x509.IPAddress(ipaddress.ip_address(ip)) for ip in san_ips
    ] + [x509.DNSName(name) for name in san_dns]

    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_subject)
        .issuer_name(ca_subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_to)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    leaf_pem = leaf_cert.public_bytes(serialization.Encoding.PEM)
    leaf_key_pem = leaf_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )

    ca_cert_path = directory / "bench-root-ca.pem"
    combined_path = directory / "combined-ca-bundle.pem"
    leaf_cert_path = directory / "leaf-cert.pem"
    leaf_key_path = directory / "leaf-key.pem"

    ca_cert_path.write_bytes(ca_pem)
    leaf_cert_path.write_bytes(leaf_pem)

    fd = os.open(leaf_key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(leaf_key_pem)

    system_ca = _find_system_ca_bundle()
    combined_bytes = (system_ca.read_bytes() + b"\n" if system_ca else b"") + ca_pem
    combined_path.write_bytes(combined_bytes)

    return EphemeralTLSBundle(
        ca_cert_path=ca_cert_path,
        combined_ca_bundle_path=combined_path,
        leaf_cert_path=leaf_cert_path,
        leaf_key_path=leaf_key_path,
    )

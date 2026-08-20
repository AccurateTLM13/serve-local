"""
TLS certificate generation and HTTPS server setup for serve-local.

Generates a self-signed localhost certificate on first run using the
`cryptography` package. Falls back with a clear message if unavailable.
"""
from __future__ import annotations

import ssl
import socket
from pathlib import Path

from .constants import SERVE_LOCAL_HOME, CONTROL_HOST, HTTPS_PORT

_CERT_PATH = SERVE_LOCAL_HOME / "localhost.pem"
_KEY_PATH = SERVE_LOCAL_HOME / "localhost.key"


def ensure_cert() -> tuple[Path, Path] | None:
    """
    Generate a self-signed cert if one doesn't exist.
    Returns (cert_path, key_path) or None if `cryptography` is not installed.
    """
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        import datetime
    except ImportError:
        print(
            "[TLS] `cryptography` package not installed — HTTPS disabled.\n"
            "      Run: pip install cryptography"
        )
        return None

    SERVE_LOCAL_HOME.mkdir(parents=True, exist_ok=True)

    if _CERT_PATH.exists() and _KEY_PATH.exists():
        return _CERT_PATH, _KEY_PATH

    print("[TLS] Generating self-signed certificate for localhost …")

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _KEY_PATH.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )

    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "localhost"),
    ])

    san = x509.SubjectAlternativeName([
        x509.DNSName("localhost"),
        x509.DNSName("*.localhost"),
        x509.IPAddress(socket.inet_aton("127.0.0.1").__class__(b"\x7f\x00\x00\x01")),
    ])

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.utcnow())
        .not_valid_after(datetime.datetime.utcnow() + datetime.timedelta(days=3650))
        .add_extension(san, critical=False)
        .sign(key, hashes.SHA256())
    )
    _CERT_PATH.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    print(f"[TLS] Certificate written to: {_CERT_PATH}")
    print("[TLS] To trust this cert, add it to your system/browser trust store.")
    print(f"[TLS] HTTPS will be available at: https://localhost:{HTTPS_PORT}")

    return _CERT_PATH, _KEY_PATH


def make_ssl_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return ctx

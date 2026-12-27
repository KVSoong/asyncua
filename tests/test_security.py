"""Tests of the server certificate validation."""

from datetime import UTC, datetime, timedelta
import ipaddress

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import pytest

from custom_components.asyncua.security import (
    CertificateValidationError,
    ServerCertificateValidator,
    TrustAnchors,
)

URI = "urn:test:server"
NOW = datetime.now(UTC)


def _name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def _certificate(subject, key, issuer, issuer_key, *, ca=False, days=30):
    return (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=60))
        .not_valid_after(NOW + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.UniformResourceIdentifier(URI),
                    x509.DNSName("plc.example"),
                    x509.IPAddress(ipaddress.ip_address("192.0.2.10")),
                ]
            ),
            critical=False,
        )
        .sign(issuer_key, hashes.SHA256())
    )


@pytest.fixture(scope="module")
def pki():
    """Return a CA, its key and a server certificate."""
    ca_key, key = (rsa.generate_private_key(65537, 2048) for _ in range(2))
    ca = _certificate("Test CA", ca_key, "Test CA", ca_key, ca=True)
    return ca, ca_key, key, _certificate("Server", key, "Test CA", ca_key)


@pytest.mark.parametrize("host", ["plc.example", "PLC.example.", "192.0.2.10", None])
def test_accepts_certificate_of_trusted_ca(pki, host):
    """Name, address and disabled host check are accepted."""
    ServerCertificateValidator(TrustAnchors([pki[0]]), host).validate(pki[3], URI)


def test_accepts_directly_trusted_certificate(pki):
    """A pinned server certificate needs no CA."""
    ServerCertificateValidator(TrustAnchors([pki[3]]), None).validate(pki[3], URI)


def _reject(anchors, certificate, status, host="plc.example", uri=URI):
    with pytest.raises(CertificateValidationError, match=status):
        ServerCertificateValidator(anchors, host).validate(certificate, uri)


def test_rejects_bad_certificates(pki):
    """Each check rejects with its own OPC UA status."""
    ca, ca_key, key, server = pki
    anchors = TrustAnchors([ca])
    _reject(anchors, server, "BadCertificateHostNameInvalid", host="other.example")
    _reject(anchors, server, "BadCertificateUriInvalid", uri="urn:other")
    expired = _certificate("Server", key, "Test CA", ca_key, days=-1)
    _reject(anchors, expired, "BadCertificateTimeInvalid")
    # Same issuer name, but signed by somebody else.
    forged = _certificate("Server", key, "Test CA", key)
    _reject(anchors, forged, "BadCertificateUntrusted")


def test_rejects_revoked_certificate(pki):
    """A certificate on the CRL of its CA is rejected."""
    ca, ca_key, _key, server = pki
    crl = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(ca.subject)
        .last_update(NOW)
        .next_update(NOW + timedelta(days=1))
        .add_revoked_certificate(
            x509.RevokedCertificateBuilder()
            .serial_number(server.serial_number)
            .revocation_date(NOW)
            .build()
        )
        .sign(ca_key, hashes.SHA256())
    )
    _reject(TrustAnchors([ca], [crl]), server, "BadCertificateRevoked")

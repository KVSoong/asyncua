"""Secure channel support for the asyncua integration.

Adds optional OPC UA security (Sign / SignAndEncrypt) to a hub:

* the client authenticates with its own application instance certificate,
* the server certificate is validated against trusted CA (or server)
  certificates and optional certificate revocation lists (CRL),
* the server certificate must name the host of the hub URL (DNS or IP SAN).

All files are read again on every (re)connect, so renewed certificates or
CRLs are picked up without restarting Home Assistant.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
import ipaddress
import logging
from pathlib import Path
from urllib.parse import urlparse

from asyncua import Client, ua
from asyncua.crypto import security_policies
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

_LOGGER = logging.getLogger(__name__)

SECURITY_MODES: dict[str, ua.MessageSecurityMode] = {
    "Sign": ua.MessageSecurityMode.Sign,
    "SignAndEncrypt": ua.MessageSecurityMode.SignAndEncrypt,
}

# Policy names as used by the OPC UA specification (and UaExpert).
SECURITY_POLICIES: tuple[str, ...] = (
    "Basic256Sha256",
    "Aes128_Sha256_RsaOaep",
    "Aes256_Sha256_RsaPss",
)


def security_policy_class(name: str) -> type[security_policies.SecurityPolicy]:
    """Return the asyncua class for an OPC UA security policy name."""
    policy = getattr(security_policies, f"SecurityPolicy{name.replace('_', '')}", None)
    if policy is None:
        raise ValueError(
            f"Security policy {name} is not supported by the installed asyncua library"
        )
    return policy


class CertificateValidationError(ua.UaError):
    """Server certificate rejected by the client."""

    def __init__(self, code: int, reason: str) -> None:
        """Store the OPC UA status code and a readable reason."""
        super().__init__(reason)
        self.code = code
        self.reason = reason

    def __str__(self) -> str:
        """Return the reason with the status code name."""
        return f"{self.reason} ({ua.StatusCode(self.code).name})"


def _load_pem_or_der(content: bytes, loader_pem, loader_der):
    """Load PEM content, falling back to DER."""
    if b"-----BEGIN" in content:
        return loader_pem(content)
    return loader_der(content)


def _load_certificates(path: Path) -> list[x509.Certificate]:
    content = path.read_bytes()
    if b"-----BEGIN" in content:
        return x509.load_pem_x509_certificates(content)
    return [x509.load_der_x509_certificate(content)]


def _load_crl(path: Path) -> x509.CertificateRevocationList:
    return _load_pem_or_der(
        path.read_bytes(), x509.load_pem_x509_crl, x509.load_der_x509_crl
    )


@dataclass
class TrustAnchors:
    """Trusted certificates and CRLs, loaded from disk."""

    certificates: list[x509.Certificate] = field(default_factory=list)
    crls: list[x509.CertificateRevocationList] = field(default_factory=list)


class ServerCertificateValidator:
    """Validate the OPC UA server certificate during session creation.

    Used as ``asyncua.Client.certificate_validator``. A certificate is accepted
    when it is valid now, carries the server ApplicationUri and the hub host in
    its subject alternative names, allows serverAuth (if an EKU is present),
    and is either trusted directly or directly issued by a trusted CA whose
    CRL (if configured) is signed by that CA and does not list it.
    """

    def __init__(self, anchors: TrustAnchors, hostname: str | None) -> None:
        """Initialize with loaded trust anchors and the expected host."""
        self._anchors = anchors
        self._hostname = hostname

    async def __call__(
        self, cert: x509.Certificate, app_description: ua.ApplicationDescription
    ) -> None:
        """Raise CertificateValidationError if the certificate is not acceptable."""
        self.validate(cert, app_description.ApplicationUri)

    def validate(self, cert: x509.Certificate, application_uri: str | None) -> None:
        """Validate the certificate (synchronous, no I/O)."""
        codes = ua.StatusCodes
        now = datetime.now(UTC)
        if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
            raise CertificateValidationError(
                codes.BadCertificateTimeInvalid,
                f"Server certificate is not valid now (valid "
                f"{cert.not_valid_before_utc:%Y-%m-%d} - {cert.not_valid_after_utc:%Y-%m-%d})",
            )

        try:
            san = cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value
        except x509.ExtensionNotFound as err:
            raise CertificateValidationError(
                codes.BadCertificateInvalid,
                "Server certificate has no subjectAltName",
            ) from err

        if application_uri and application_uri not in san.get_values_for_type(
            x509.UniformResourceIdentifier
        ):
            raise CertificateValidationError(
                codes.BadCertificateUriInvalid,
                f"Server certificate does not contain ApplicationUri {application_uri}",
            )

        if self._hostname is not None and not _host_in_san(self._hostname, san):
            raise CertificateValidationError(
                codes.BadCertificateHostNameInvalid,
                f"Server certificate is not issued for host {self._hostname}",
            )

        try:
            eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        except x509.ExtensionNotFound:
            eku = None
        if eku is not None and ExtendedKeyUsageOID.SERVER_AUTH not in eku:
            raise CertificateValidationError(
                codes.BadCertificateUseNotAllowed,
                "Server certificate does not allow serverAuth",
            )

        issuer = self._trusted_issuer(cert, now)
        if issuer is not None:
            self._check_revocation(cert, issuer, now)

    def _trusted_issuer(
        self, cert: x509.Certificate, now: datetime
    ) -> x509.Certificate | None:
        """Return the trusted CA that issued the certificate.

        Return None if the certificate itself is trusted.
        """
        fingerprint = cert.fingerprint(cert.signature_hash_algorithm)
        for anchor in self._anchors.certificates:
            if anchor.fingerprint(cert.signature_hash_algorithm) == fingerprint:
                return None
        for anchor in self._anchors.certificates:
            if anchor.subject != cert.issuer or not _is_ca(anchor):
                continue
            if not anchor.not_valid_before_utc <= now <= anchor.not_valid_after_utc:
                continue
            try:
                cert.verify_directly_issued_by(anchor)
            except (InvalidSignature, ValueError, TypeError):
                continue
            return anchor
        raise CertificateValidationError(
            ua.StatusCodes.BadCertificateUntrusted,
            f"Server certificate issued by {cert.issuer.rfc4514_string()} is not trusted",
        )

    def _check_revocation(
        self, cert: x509.Certificate, issuer: x509.Certificate, now: datetime
    ) -> None:
        for crl in self._anchors.crls:
            if crl.issuer != issuer.subject:
                continue
            if not crl.is_signature_valid(issuer.public_key()):
                raise CertificateValidationError(
                    ua.StatusCodes.BadCertificateRevocationUnknown,
                    "CRL signature is not valid for the issuing CA",
                )
            if crl.next_update_utc is not None and crl.next_update_utc < now:
                _LOGGER.warning(
                    "CRL of %s expired on %s, still used",
                    issuer.subject.rfc4514_string(),
                    crl.next_update_utc,
                )
            if crl.get_revoked_certificate_by_serial_number(cert.serial_number):
                raise CertificateValidationError(
                    ua.StatusCodes.BadCertificateRevoked,
                    f"Server certificate {cert.serial_number:x} is revoked",
                )


def _is_ca(cert: x509.Certificate) -> bool:
    try:
        return cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        return False


def _host_in_san(host: str, san: x509.SubjectAlternativeName) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host.casefold().rstrip(".") in (
            name.casefold().rstrip(".") for name in san.get_values_for_type(x509.DNSName)
        )
    return address in san.get_values_for_type(x509.IPAddress)


@dataclass
class HubSecurity:
    """Security settings of one hub."""

    policy: str
    mode: str
    certificate: str
    private_key: str
    private_key_password: str | None = None
    application_uri: str | None = None
    trusted_certificates: list[str] = field(default_factory=list)
    certificate_revocation_lists: list[str] = field(default_factory=list)
    verify_hostname: bool = True
    # Also log in with an X509 user identity token (same certificate and key).
    certificate_user_token: bool = False

    def _read_files(self) -> tuple[bytes, bytes, str | None, TrustAnchors]:
        """Read certificate, key and trust anchors (blocking I/O)."""
        certificate = Path(self.certificate).read_bytes()
        private_key = Path(self.private_key).read_bytes()
        client_cert = _load_certificates(Path(self.certificate))[0]
        application_uri = self.application_uri or _first_uri(client_cert)
        anchors = TrustAnchors()
        for path in self.trusted_certificates:
            anchors.certificates.extend(_load_certificates(Path(path)))
        for path in self.certificate_revocation_lists:
            anchors.crls.append(_load_crl(Path(path)))
        return certificate, private_key, application_uri, anchors

    async def async_apply(self, client: Client, url: str) -> None:
        """Configure the client for a secure channel. Call before connect()."""
        certificate, private_key, application_uri, anchors = (
            await asyncio.get_running_loop().run_in_executor(None, self._read_files)
        )
        if application_uri is None:
            raise ValueError(
                f"No application_uri configured and none found in {self.certificate}"
            )
        client.application_uri = application_uri

        if anchors.certificates:
            hostname = urlparse(url).hostname if self.verify_hostname else None
            client.certificate_validator = ServerCertificateValidator(anchors, hostname)
        else:
            _LOGGER.warning(
                "No trusted_certificates configured for %s: the server certificate "
                "is NOT validated",
                url,
            )

        der_certificate = _to_der_certificate(certificate)
        der_private_key = _to_der_private_key(private_key, self.private_key_password)
        await client.set_security(
            security_policy_class(self.policy),
            certificate=der_certificate,
            private_key=der_private_key,
            mode=SECURITY_MODES[self.mode],
        )
        if self.certificate_user_token:
            await client.load_client_certificate(der_certificate)
            await client.load_private_key(der_private_key)


def _first_uri(cert: x509.Certificate) -> str | None:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return None
    uris = san.get_values_for_type(x509.UniformResourceIdentifier)
    return uris[0] if uris else None


def _to_der_certificate(content: bytes) -> bytes:
    """Return the client certificate as DER bytes.

    asyncua guesses the format from the file extension, so passing bytes in a
    known format avoids misreading e.g. a PEM file named ``client.crt``.
    """
    if b"-----BEGIN" not in content:
        return content
    return x509.load_pem_x509_certificates(content)[0].public_bytes(
        serialization.Encoding.DER
    )


def _to_der_private_key(content: bytes, password: str | None) -> bytes:
    """Return the private key as unencrypted PKCS#8 DER bytes (in memory only)."""
    pwd = password.encode() if password else None
    if b"-----BEGIN" in content:
        key = serialization.load_pem_private_key(content, password=pwd)
    else:
        key = serialization.load_der_private_key(content, password=pwd)
    return key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )

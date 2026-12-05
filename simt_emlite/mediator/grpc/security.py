"""Explicit transport and authorization settings shared by mediator endpoints."""

import os
import re
from datetime import UTC, datetime

from cryptography import x509
from simt_emlite.util.logging import get_logger

from .util import decode_b64_secret_to_bytes

logger = get_logger(__name__, __file__)


def tls_material(side: str) -> tuple[bytes, bytes, bytes] | None:
    """Return certificate, key and trust root; plaintext requires explicit opt-in."""
    names = (f"MEDIATOR_{side}_CERT", f"MEDIATOR_{side}_KEY", "MEDIATOR_CA_CERT")
    values = [os.environ.get(name, "").strip() for name in names]
    if (
        not any(values)
        and os.environ.get("MEDIATOR_ALLOW_INSECURE", "").lower() == "true"
    ):
        return None
    if not all(values):
        missing = ", ".join(name for name, value in zip(names, values) if not value)
        raise ValueError(f"Missing mTLS credentials: {missing}")
    cert, key, ca = (decode_b64_secret_to_bytes(value) for value in values)
    now = datetime.now(UTC)
    for label, pem in ((names[0], cert), (names[2], ca)):
        certificates = x509.load_pem_x509_certificates(pem)
        if not certificates:
            raise ValueError(f"{label} contains no certificates")
        for certificate in certificates:
            if (
                not certificate.not_valid_before_utc
                <= now
                < certificate.not_valid_after_utc
            ):
                raise ValueError(
                    f"{label} contains an expired or not-yet-valid certificate"
                )
            if (certificate.not_valid_after_utc - now).days < 30:
                logger.warning(
                    "TLS certificate expires soon",
                    variable=label,
                    expires=certificate.not_valid_after_utc.isoformat(),
                )
    return cert, key, ca


def authorization_settings() -> tuple[str, frozenset[int]]:
    """Validate settings at startup, including the retired authorization bypass."""
    if os.environ.get("DISABLE_CERT_AUTH", "").lower() == "true":
        raise ValueError(
            "DISABLE_CERT_AUTH=true is no longer supported; use "
            "MEDIATOR_AUTHORIZATION_MODE=audit for a staged role rollout"
        )
    mode = os.environ.get("MEDIATOR_AUTHORIZATION_MODE", "enforce").lower()
    if mode not in {"enforce", "audit"}:
        raise ValueError("MEDIATOR_AUTHORIZATION_MODE must be enforce or audit")
    raw = os.environ.get("MEDIATOR_REVOKED_SERIALS", "").strip()
    serials: set[int] = set()
    if raw:
        for token in raw.split(","):
            token = token.strip()
            if not re.fullmatch(r"[0-9a-fA-F]+", token) or int(token, 16) <= 0:
                raise ValueError(
                    "MEDIATOR_REVOKED_SERIALS must contain positive hex serials"
                )
            serials.add(int(token, 16))
    return mode, frozenset(serials)

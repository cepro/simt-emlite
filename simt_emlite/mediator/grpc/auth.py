"""Authentication and authorization utilities for gRPC server.

This module provides:
- Client identity extraction from mTLS peer certificates
- Role-based and client-specific authorization
- gRPC interceptor for enforcing authorization on all methods
"""

import grpc
from typing import Callable, Any, cast
from dataclasses import dataclass
from datetime import UTC, datetime
from cryptography import x509
from cryptography.x509.oid import NameOID

from simt_emlite.util.logging import get_logger

logger = get_logger(__name__, __file__)


@dataclass
class ClientIdentity:
    """Represents the authenticated client from certificate."""

    client_id: str  # CN from certificate (e.g., "company-xyz-api")
    role: str | None  # OU from certificate (e.g., "partner", "internal")
    certificate: x509.Certificate


def extract_client_identity(context: grpc.ServicerContext) -> ClientIdentity | None:
    """
    Extract client identity (CN and OU) from peer certificate.

    gRPC exposes peer identity info via auth_context() after TLS handshake.

    Returns:
        ClientIdentity with client_id and optional role, or None if no cert auth.
    """
    auth_context = context.auth_context()
    if not auth_context:
        return None

    # Extract Common Name (client identifier)
    cn_values = auth_context.get("x509_common_name")
    if not cn_values:
        return None

    raw = cn_values[0]
    client_id_str: str
    if isinstance(raw, bytes):
        client_id_str = raw.decode("utf-8")
    elif isinstance(raw, str):
        client_id_str = raw
    else:
        client_id_str = str(raw)

    if not client_id_str:
        return None

    # Extract Organizational Unit (role) from subject
    # gRPC auth_context provides the full x509_pem_cert which we can parse
    try:
        # grpc stubs mistype auth_context values; at runtime each is a list of bytes
        pem = cast(list[bytes], auth_context["x509_pem_cert"])[0]
        cert = x509.load_pem_x509_certificate(
            pem if isinstance(pem, bytes) else pem.encode()
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    ou = cert.subject.get_attributes_for_oid(NameOID.ORGANIZATIONAL_UNIT_NAME)
    role = str(ou[0].value) if ou else None
    return ClientIdentity(client_id=client_id_str, role=role, certificate=cert)


# ============================================================================
# PERMISSION DEFINITIONS
# ============================================================================

# Define which methods each role can access
# Method names are the full gRPC method path
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "internal": {
        # Internal clients can do everything
        "/EmliteMediatorService/readElement",
        "/EmliteMediatorService/writeElement",
        "/EmliteMediatorService/sendRawMessage",
        "/InfoService/GetInfo",
        "/InfoService/GetMeters",
    },
    "partner": {
        # Partners can read from meters and get info
        "/EmliteMediatorService/readElement",
        "/InfoService/GetInfo",
        "/InfoService/GetMeters",
    },
    "readonly": {
        # Read-only access for monitoring
        "/InfoService/GetInfo",
        "/InfoService/GetMeters",
    },
}

# Override permissions for specific clients (optional)
# Use this for special cases where a specific client needs different access
# than their role would normally allow
CLIENT_PERMISSIONS: dict[str, set[str]] = {
    # Example entries - customize as needed:
    # "company-xyz-api": {
    #     "/EmliteMediatorService/readElement",
    #     "/EmliteMediatorService/writeElement",  # Special write permission
    #     "/InfoService/GetInfo",
    # },
}


def check_permission(identity: ClientIdentity, method: str) -> bool:
    """
    Check if client has permission to call the method.

    Priority:
    1. Check client-specific permissions first (overrides role)
    2. Fall back to role-based permissions
    3. Deny if the client has no recognised role

    Args:
        identity: The authenticated client identity
        method: The full gRPC method path (e.g., "/EmliteMediatorService/readElement")

    Returns:
        True if authorized, False otherwise
    """
    # Client-specific override takes priority
    if identity.client_id in CLIENT_PERMISSIONS:
        return method in CLIENT_PERMISSIONS[identity.client_id]

    # Role-based permission
    if identity.role and identity.role in ROLE_PERMISSIONS:
        return method in ROLE_PERMISSIONS[identity.role]

    # No recognised role — deny by default
    logger.warning(
        "access denied: client has no recognised role",
        client_id=identity.client_id,
        role=identity.role,
        method=method,
    )
    return False


# ============================================================================
# gRPC INTERCEPTOR
# ============================================================================


class AuthorizationInterceptor(grpc.ServerInterceptor):
    """
    Server interceptor that checks client authorization before method execution.

    If authorization fails, aborts with PERMISSION_DENIED status.
    The client receives a grpc.RpcError with the denial message.
    """

    def __init__(
        self, mode: str = "enforce", revoked_serials: frozenset[int] = frozenset()
    ) -> None:
        if mode not in {"enforce", "audit"}:
            raise ValueError("Authorization mode must be enforce or audit")
        self.mode = mode
        self.revoked_serials = revoked_serials

    def intercept_service(
        self, continuation: Callable, handler_call_details: grpc.HandlerCallDetails
    ) -> grpc.RpcMethodHandler | None:
        """Intercept and authorize incoming requests."""
        method = handler_call_details.method

        # Get the original handler
        handler = continuation(handler_call_details)

        if handler is None:
            return handler

        # Wrap the handler to add authorization check
        return self._wrap_handler(handler, method)

    def _wrap_handler(
        self, handler: grpc.RpcMethodHandler, method: str
    ) -> grpc.RpcMethodHandler:
        """Wrap the handler with authorization logic."""
        if handler.unary_unary:
            return grpc.unary_unary_rpc_method_handler(
                self._authorize_unary(handler.unary_unary, method),
                request_deserializer=handler.request_deserializer,
                response_serializer=handler.response_serializer,
            )
        # Streaming RPCs are not supported; deny them unconditionally.
        logger.warning(
            "streaming rpc not supported, method will be blocked", method=method
        )
        return grpc.unary_unary_rpc_method_handler(
            self._deny_unsupported(method),
        )

    def _deny_unsupported(
        self, method: str
    ) -> Callable[[Any, grpc.ServicerContext], Any]:
        """Return a handler that always aborts with UNIMPLEMENTED for unsupported RPC types."""

        def _handler(request: Any, context: grpc.ServicerContext) -> Any:
            context.abort(
                grpc.StatusCode.UNIMPLEMENTED,
                "Streaming RPCs are not supported on this server.",
            )
            return None

        return _handler

    def _authorize_unary(
        self, original_handler: Callable, method: str
    ) -> Callable[[Any, grpc.ServicerContext], Any]:
        """Create an authorized version of the unary handler."""

        def authorized_handler(request: Any, context: grpc.ServicerContext) -> Any:
            # Extract client identity from certificate
            identity = extract_client_identity(context)

            if identity is None:
                # No certificate presented — deny the request.
                logger.warning("unauthenticated request rejected", method=method)
                context.abort(
                    grpc.StatusCode.UNAUTHENTICATED,
                    "Client certificate required.",
                )
                return None

            # Apply revocation and expiry on every call, including existing TLS channels.
            cert = identity.certificate
            now = datetime.now(UTC)
            if cert.serial_number in self.revoked_serials or not (
                cert.not_valid_before_utc <= now < cert.not_valid_after_utc
            ):
                logger.warning(
                    "revoked or invalid client certificate rejected",
                    client_id=identity.client_id,
                )
                context.abort(
                    grpc.StatusCode.UNAUTHENTICATED, "Client certificate rejected."
                )
                return None

            # Audit mode retains authentication/revocation while logging role violations.
            if not check_permission(identity, method):
                logger.warning(
                    "role permission denied"
                    if self.mode == "enforce"
                    else "role permission would be denied",
                    client_id=identity.client_id,
                    role=identity.role,
                    method=method,
                    mode=self.mode,
                )
                if self.mode == "enforce":
                    context.abort(
                        grpc.StatusCode.PERMISSION_DENIED, "Permission denied."
                    )
                    return None

            # Log successful auth at debug level
            logger.debug(
                "authorized",
                client_id=identity.client_id,
                role=identity.role,
                method=method,
            )

            # Call the original handler
            return original_handler(request, context)

        return authorized_handler

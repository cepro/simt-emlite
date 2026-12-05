import os
import signal
import sys
from concurrent import futures

import grpc
from simt_emlite.util.logging import get_logger

from .generated.mediator_pb2_grpc import (
    add_EmliteMediatorServiceServicer_to_server,
    add_InfoServiceServicer_to_server,
)
from .info_service import EmliteInfoServiceServicer
from .mediator_service import EmliteMediatorServicer
from .meter_registry import MeterRegistry
from .auth import AuthorizationInterceptor
from .security import authorization_settings, tls_material

logger = get_logger(__name__, __file__)

LISTEN_PORT = os.environ.get("LISTEN_PORT", "50051")
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", "30"))

esco_code = os.environ.get("ESCO")


def shutdown_handler(signal_num, frame):
    logger.info("Server shutting down...")
    sys.exit(0)


def serve():
    # Reject security misconfiguration before contacting the database or listening.
    material = tls_material("SERVER")
    mode, revoked_serials = authorization_settings()
    try:
        registry = MeterRegistry(esco_code=esco_code)
        registry.refresh_from_db()
    except Exception as e:
        logger.error(f"Failed to initialize MeterRegistry: {e}")
        sys.exit(1)

    interceptors: list[grpc.ServerInterceptor] = []
    if material is not None:
        interceptors.append(AuthorizationInterceptor(mode, revoked_serials))
        if mode == "audit":
            logger.warning(
                "role authorization is in audit mode; violations will be allowed"
            )

    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=MAX_WORKERS),
        interceptors=interceptors,
    )

    # Register Services
    add_EmliteMediatorServiceServicer_to_server(
        EmliteMediatorServicer(registry), server
    )
    add_InfoServiceServicer_to_server(EmliteInfoServiceServicer(), server)

    listen_address = f"0.0.0.0:{LISTEN_PORT}"

    if material is not None:
        try:
            server_cert, server_key, ca_cert = material

            server_credentials = grpc.ssl_server_credentials(
                [(server_key, server_cert)],
                root_certificates=ca_cert,
                require_client_auth=True,
            )

            logger.debug(f"add_secure_port [{listen_address}]")
            server.add_secure_port(listen_address, server_credentials)
        except Exception as e:
            logger.error(f"Failed to setup SSL credentials: {e}")
            sys.exit(1)
    else:
        logger.warning("plaintext mediator enabled explicitly for local development")
        logger.debug(f"add_insecure_port [{listen_address}]")
        server.add_insecure_port(listen_address)

    logger.info(f"Server starting with {MAX_WORKERS} workers")

    server.start()
    server.wait_for_termination()


if __name__ == "__main__":
    import argparse
    import logging

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable verbose logging"
    )
    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
        logger.debug("Verbose logging enabled")

    signal.signal(signal.SIGINT, shutdown_handler)
    serve()

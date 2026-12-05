"""Security regressions using disposable certificates, never workstation credentials."""

import base64
import contextlib
import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import grpc
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from simt_emlite.cli import certs
from simt_emlite.mediator.grpc.auth import AuthorizationInterceptor
from simt_emlite.mediator.grpc.client import EmliteMediatorGrpcClient
from simt_emlite.mediator.grpc.security import authorization_settings, tls_material

from simt_emlite.mediator.grpc.auth import (
    GET_INFO as INFO,
    READ_ELEMENT as READ,
    SEND_RAW_MESSAGE as RAW,
    WRITE_ELEMENT as WRITE,
)
from simt_emlite.mediator.grpc.generated import mediator_pb2


class Certificates(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.pem_key = cls.key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        cls.ca = cls.issue("test CA", ca=True, days=365)
        cls.server = cls.issue("cepro-mediators", server=True)
        cls.partner = cls.issue("partner-one", role="partner")
        cls.internal = cls.issue("scheduler", role="internal")
        cls.readonly = cls.issue("monitor", role="readonly")
        cls.roleless = cls.issue("legacy")
        cls.expired = cls.issue("expired", role="internal", days=-1)
        cls.future = cls.issue("future", role="internal", future=True)

    @classmethod
    def issue(
        cls,
        cn: str,
        role: str | None = None,
        ca: bool = False,
        server: bool = False,
        days: int = 90,
        future: bool = False,
    ) -> x509.Certificate:
        now = datetime.now(UTC)
        attrs = [x509.NameAttribute(NameOID.COMMON_NAME, cn)]
        if role:
            attrs.append(x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, role))
        name = x509.Name(attrs)
        builder = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name if ca else cls.ca.subject)
            .public_key(cls.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(
                now + timedelta(days=1) if future else now - timedelta(days=2)
            )
            .not_valid_after(now + timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca, 0 if ca else None), True)
            .add_extension(
                x509.KeyUsage(True, False, not ca, False, False, ca, ca, False, False),
                True,
            )
        )
        if not ca:
            builder = builder.add_extension(
                x509.ExtendedKeyUsage(
                    [
                        ExtendedKeyUsageOID.SERVER_AUTH
                        if server
                        else ExtendedKeyUsageOID.CLIENT_AUTH
                    ]
                ),
                False,
            )
        if server:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName("cepro-mediators")]), False
            )
        return builder.sign(cls.key, hashes.SHA256())

    @staticmethod
    def pem(cert: x509.Certificate) -> bytes:
        return cert.public_bytes(serialization.Encoding.PEM)

    def context(self, cert: x509.Certificate | None) -> Mock:
        ctx = Mock()
        ctx.auth_context.return_value = (
            {}
            if cert is None
            else {
                "x509_common_name": [
                    cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[
                        0
                    ].value.encode()
                ],
                "x509_pem_cert": [self.pem(cert)],
            }
        )
        ctx.abort.side_effect = Denied
        return ctx


class Denied(Exception):
    pass


class TestAuthorization(Certificates):
    def test_role_table_uses_real_wire_method_paths(self) -> None:
        from simt_emlite.mediator.grpc.auth import ROLE_PERMISSIONS

        wire = {
            f"/{service.full_name}/{method.name}"
            for service in mediator_pb2.DESCRIPTOR.services_by_name.values()
            for method in service.methods
        }
        self.assertEqual(ROLE_PERMISSIONS["internal"], wire)
        for role, methods in ROLE_PERMISSIONS.items():
            with self.subTest(role=role):
                self.assertLessEqual(methods, wire)

    def test_role_matrix_and_unknown_methods(self) -> None:
        for cert, method, allowed in [
            (self.internal, WRITE, True),
            (self.internal, RAW, True),
            (self.partner, READ, True),
            (self.partner, WRITE, False),
            (self.partner, RAW, False),
            (self.readonly, INFO, True),
            (self.readonly, READ, False),
            (self.roleless, READ, False),
            (self.internal, "/Unknown/method", False),
        ]:
            with self.subTest(cert=cert.subject, method=method):
                handler = Mock(return_value=b"ok")
                wrapped = AuthorizationInterceptor()._authorize_unary(handler, method)
                ctx = self.context(cert)
                if allowed:
                    self.assertEqual(wrapped(b"", ctx), b"ok")
                else:
                    with self.assertRaises(Denied):
                        wrapped(b"", ctx)
                    ctx.abort.assert_called_once_with(
                        grpc.StatusCode.PERMISSION_DENIED, "Permission denied."
                    )
                    handler.assert_not_called()

    def test_audit_logs_role_violation_but_allows_call(self) -> None:
        handler = Mock(return_value=b"ok")
        with patch("simt_emlite.mediator.grpc.auth.logger") as log:
            wrapped = AuthorizationInterceptor("audit")._authorize_unary(handler, WRITE)
            self.assertEqual(wrapped(b"", self.context(self.partner)), b"ok")
            self.assertIn("would be denied", log.warning.call_args.args[0])

    def test_audit_never_bypasses_authentication_revocation_or_expiry(self) -> None:
        for cert in (None, self.partner, self.expired, self.future):
            with self.subTest(cert=cert):
                interceptor = AuthorizationInterceptor(
                    "audit", frozenset({self.partner.serial_number})
                )
                handler = Mock()
                ctx = self.context(cert)
                with self.assertRaises(Denied):
                    interceptor._authorize_unary(handler, WRITE)(b"", ctx)
                self.assertEqual(
                    ctx.abort.call_args.args[0], grpc.StatusCode.UNAUTHENTICATED
                )
                handler.assert_not_called()


class TestConfiguration(Certificates):
    def test_missing_partial_empty_and_malformed_credentials_fail_even_with_opt_in(
        self,
    ):
        for values in (
            {},
            {"MEDIATOR_CLIENT_CERT": ""},
            {"MEDIATOR_CA_CERT": "bad", "MEDIATOR_ALLOW_INSECURE": "true"},
            dict.fromkeys(
                ["MEDIATOR_CLIENT_CERT", "MEDIATOR_CLIENT_KEY", "MEDIATOR_CA_CERT"],
                "bad",
            ),
        ):
            with (
                self.subTest(values=values),
                patch.dict(os.environ, values, clear=True),
            ):
                with self.assertRaises(ValueError):
                    tls_material("CLIENT")

    def test_explicit_plaintext_opt_in(self) -> None:
        with patch.dict(os.environ, {"MEDIATOR_ALLOW_INSECURE": "true"}, clear=True):
            self.assertIsNone(tls_material("CLIENT"))
            self.assertIsNone(tls_material("SERVER"))

    def test_client_refuses_missing_credentials_before_creating_channel(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("grpc.insecure_channel") as channel,
        ):
            with self.assertRaises(ValueError):
                EmliteMediatorGrpcClient()
            channel.assert_not_called()

    def test_server_refuses_misconfiguration_before_database_or_listener(self) -> None:
        from simt_emlite.mediator.grpc import server

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(server, "MeterRegistry") as registry,
        ):
            with self.assertRaises(ValueError):
                server.serve()
            registry.assert_not_called()

    def test_invalid_authorization_settings_fail(self) -> None:
        for values in (
            {"DISABLE_CERT_AUTH": "true"},
            {"MEDIATOR_AUTHORIZATION_MODE": "typo"},
            {"MEDIATOR_REVOKED_SERIALS": "a,garbage"},
            {"MEDIATOR_REVOKED_SERIALS": "0"},
            {"MEDIATOR_REVOKED_SERIALS": "a,"},
        ):
            with (
                self.subTest(values=values),
                patch.dict(os.environ, values, clear=True),
            ):
                with self.assertRaises(ValueError):
                    authorization_settings()
        with patch.dict(
            os.environ, {"MEDIATOR_REVOKED_SERIALS": "00AB, cd"}, clear=True
        ):
            self.assertEqual(
                authorization_settings(), ("enforce", frozenset({0xAB, 0xCD}))
            )

    def test_expired_material_is_rejected(self) -> None:
        values = {
            "MEDIATOR_CLIENT_CERT": base64.b64encode(self.pem(self.expired)).decode(),
            "MEDIATOR_CLIENT_KEY": base64.b64encode(self.pem_key).decode(),
            "MEDIATOR_CA_CERT": base64.b64encode(self.pem(self.ca)).decode(),
        }
        with patch.dict(os.environ, values, clear=True):
            with self.assertRaisesRegex(ValueError, "expired"):
                tls_material("CLIENT")


class TestOrchestratedSecurity(Certificates):
    def test_adapters_forward_tls_role_mode_and_revocations(self) -> None:
        from simt_emlite.orchestrate.adapter.base_adapter import BaseAdapter

        values = {
            "MEDIATOR_SERVER_CERT": base64.b64encode(self.pem(self.server)).decode(),
            "MEDIATOR_SERVER_KEY": base64.b64encode(self.pem_key).decode(),
            "MEDIATOR_CA_CERT": base64.b64encode(self.pem(self.ca)).decode(),
            "MEDIATOR_AUTHORIZATION_MODE": "audit",
            "MEDIATOR_REVOKED_SERIALS": "a,b",
        }
        with (
            patch.object(BaseAdapter, "__abstractmethods__", set()),
            patch.dict(os.environ, values, clear=True),
        ):
            adapter = BaseAdapter()
            env = adapter._env_vars("127.0.0.1", use_cert_auth=True)
            self.assertEqual(
                env["MEDIATOR_SERVER_CERT"], values["MEDIATOR_SERVER_CERT"]
            )
            self.assertEqual(env["MEDIATOR_AUTHORIZATION_MODE"], "audit")
            self.assertEqual(env["MEDIATOR_REVOKED_SERIALS"], "a,b")
            with self.assertRaises(ValueError):
                adapter._env_vars("127.0.0.1", use_cert_auth=False)

    def test_orchestrated_plaintext_requires_explicit_opt_in(self) -> None:
        from simt_emlite.orchestrate.adapter.base_adapter import BaseAdapter

        with (
            patch.object(BaseAdapter, "__abstractmethods__", set()),
            patch.dict(os.environ, {}, clear=True),
        ):
            adapter = BaseAdapter()
            with self.assertRaises(ValueError):
                adapter._env_vars("127.0.0.1", use_cert_auth=False)
            os.environ["MEDIATOR_ALLOW_INSECURE"] = "true"
            env = adapter._env_vars("127.0.0.1", use_cert_auth=False)
            self.assertEqual(env["MEDIATOR_ALLOW_INSECURE"], "true")
            with self.assertRaises(Exception):
                adapter._env_vars("127.0.0.1", use_cert_auth=True)


class TestLifecycle(Certificates):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patcher = patch.object(certs, "CERTS_BASE_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env = self.root / "test"
        (self.env / "ca").mkdir(parents=True)
        (self.env / "clients").mkdir()
        (self.env / "ca/ca.cert").write_bytes(self.pem(self.ca))
        (self.env / "ca/ca.key").write_bytes(self.pem_key)
        self.client = self.env / "clients/partner.cert"
        self.client.write_bytes(self.pem(self.partner))

    def test_check_reads_files_and_detects_expiry_and_missing_environment(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(certs.check_expiry("test"), 0)
            (self.env / "clients/expired.cert").write_bytes(self.pem(self.expired))
            self.assertEqual(certs.check_expiry("test"), 1)
            self.assertEqual(certs.check_expiry("missing"), 1)

    def test_revoke_outputs_complete_serial_list_and_rejects_other_ca(self) -> None:
        second = self.env / "clients/second.cert"
        second.write_bytes(self.pem(self.internal))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            certs.revoke_certificate("test", str(self.client))
            certs.revoke_certificate("test", str(second))
        serials = json.loads((self.env / "revoked.json").read_text())
        self.assertEqual(
            set(serials),
            {format(c.serial_number, "x") for c in [self.partner, self.internal]},
        )
        self.assertIn(",".join(sorted(serials)), output.getvalue())
        with self.assertRaises(ValueError):
            certs.revoke_certificate("test", str(self.env / "ca/ca.cert"))
        (self.env / "ca/ca.cert").write_bytes(self.pem(self.issue("other CA", ca=True)))
        with self.assertRaises(ValueError):
            certs.revoke_certificate("test", str(self.client))

    def test_private_output_is_opt_in_and_ca_key_is_never_printed(self) -> None:
        key = self.env / "ca/ca.key"
        for prefix, show in [("MEDIATOR_CLIENT", False), ("MEDIATOR_CA", True)]:
            with (
                self.subTest(prefix=prefix),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                certs.print_base64_output(
                    key, self.client, prefix, show_private_key=show
                )
                self.assertNotIn(
                    base64.b64encode(self.pem_key).decode(), output.getvalue()
                )
        with contextlib.redirect_stdout(io.StringIO()) as output:
            certs.print_base64_output(
                key, self.client, "MEDIATOR_CLIENT", show_private_key=True
            )
        self.assertIn(base64.b64encode(self.pem_key).decode(), output.getvalue())

    def test_encrypted_key_round_trip_and_private_permissions(self) -> None:
        path = self.env / "ca/encrypted.key"
        with contextlib.redirect_stdout(io.StringIO()):
            certs.save_key(self.key, path, b"test-password")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertIn(b"ENCRYPTED PRIVATE KEY", path.read_bytes())
        with patch.object(certs.getpass, "getpass", return_value="test-password"):
            self.assertEqual(
                certs.load_key(path).public_key().public_numbers(),
                self.key.public_key().public_numbers(),
            )

    def test_issuer_validity_limits_and_server_san(self) -> None:
        with self.assertRaises(ValueError):
            certs.validate_issuer(self.key, self.ca, 366)
        with self.assertRaises(ValueError):
            certs.validate_issuer(self.key, self.ca, 0)
        with self.assertRaises(ValueError):
            certs.get_env_dir("../escape")
        with contextlib.redirect_stdout(io.StringIO()):
            certs.generate_server("test", 30)
        server = certs.load_cert(self.env / "server/server.cert")
        sans = server.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value
        self.assertIn("cepro-mediators", sans.get_values_for_type(x509.DNSName))


class TestRealMutualTLS(Certificates):
    def setUp(self) -> None:
        self.interceptor = AuthorizationInterceptor()
        self.server_instance = grpc.server(
            ThreadPoolExecutor(max_workers=2), interceptors=[self.interceptor]
        )
        handlers = {
            "readElement": grpc.unary_unary_rpc_method_handler(lambda req, ctx: b"ok"),
            "writeElement": grpc.unary_unary_rpc_method_handler(lambda req, ctx: b"ok"),
        }
        self.server_instance.add_generic_rpc_handlers(
            [
                grpc.method_handlers_generic_handler(
                    mediator_pb2.DESCRIPTOR.services_by_name[
                        "EmliteMediatorService"
                    ].full_name,
                    handlers,
                )
            ]
        )
        credentials = grpc.ssl_server_credentials(
            [(self.pem_key, self.pem(self.server))],
            self.pem(self.ca),
            require_client_auth=True,
        )
        port = self.server_instance.add_secure_port("127.0.0.1:0", credentials)
        self.server_instance.start()
        self.address = f"127.0.0.1:{port}"
        self.addCleanup(lambda: self.server_instance.stop(0).wait())

    def channel(
        self,
        cert: x509.Certificate | None = None,
        name: str = "cepro-mediators",
        ca: x509.Certificate | None = None,
    ) -> grpc.Channel:
        credentials = grpc.ssl_channel_credentials(
            self.pem(ca or self.ca),
            self.pem_key if cert else None,
            self.pem(cert) if cert else None,
        )
        channel = grpc.secure_channel(
            self.address,
            credentials,
            options=(("grpc.ssl_target_name_override", name),),
        )
        self.addCleanup(channel.close)
        return channel

    def test_partner_can_read_but_cannot_write_on_real_tls_channel(self) -> None:
        channel = self.channel(self.partner)
        self.assertEqual(channel.unary_unary(READ)(b"", timeout=3), b"ok")
        with self.assertRaises(grpc.RpcError) as error:
            channel.unary_unary(WRITE)(b"", timeout=3)
        self.assertEqual(error.exception.code(), grpc.StatusCode.PERMISSION_DENIED)
        self.assertEqual(
            self.channel(self.internal).unary_unary(WRITE)(b"", timeout=3), b"ok"
        )

    def test_missing_certificate_and_wrong_server_name_fail_handshake(self) -> None:
        for cert, name in [(None, "cepro-mediators"), (self.internal, "wrong-host")]:
            with self.subTest(name=name), self.assertRaises(grpc.RpcError) as error:
                self.channel(cert, name).unary_unary(READ)(b"", timeout=2)
            self.assertEqual(error.exception.code(), grpc.StatusCode.UNAVAILABLE)

    def test_audit_still_checks_revocation_on_an_existing_channel(self) -> None:
        self.interceptor.mode = "audit"
        channel = self.channel(self.partner)
        self.assertEqual(channel.unary_unary(WRITE)(b"", timeout=3), b"ok")
        self.interceptor.revoked_serials = frozenset({self.partner.serial_number})
        with self.assertRaises(grpc.RpcError) as error:
            channel.unary_unary(WRITE)(b"", timeout=3)
        self.assertEqual(error.exception.code(), grpc.StatusCode.UNAUTHENTICATED)

    def test_untrusted_server_and_expired_client_fail_handshake(self) -> None:
        other_ca = self.issue("untrusted CA", ca=True)
        for cert, ca in [(self.internal, other_ca), (self.expired, self.ca)]:
            with (
                self.subTest(cert=cert.subject),
                self.assertRaises(grpc.RpcError) as error,
            ):
                self.channel(cert, ca=ca).unary_unary(READ)(b"", timeout=2)
            self.assertEqual(error.exception.code(), grpc.StatusCode.UNAVAILABLE)
